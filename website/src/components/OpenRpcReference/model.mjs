export function resolve(document, value, seen = new Set()) {
  if (!value || typeof value !== 'object' || typeof value.$ref !== 'string') return value;
  const ref = value.$ref;
  if (!ref.startsWith('#/') || seen.has(ref)) throw new Error(`Unsupported or cyclic OpenRPC reference: ${ref}`);
  const target = ref.slice(2).split('/').map(key => key.replaceAll('~1', '/').replaceAll('~0', '~'))
    .reduce((node, key) => node?.[key], document);
  if (target === undefined) throw new Error(`Missing OpenRPC reference: ${ref}`);
  const {$ref, ...siblings} = value;
  const resolved = resolve(document, target, new Set([...seen, ref]));
  if (typeof resolved === 'boolean') return resolved ? (Object.keys(siblings).length ? siblings : true) : false;
  const annotations = ['title', 'description', 'default', 'examples'];
  const intersects = Object.keys(siblings).some(key => !annotations.includes(key) && Object.hasOwn(resolved, key) &&
    JSON.stringify(resolved[key]) !== JSON.stringify(siblings[key]));
  return {...resolved, ...siblings, ...(intersects ? {allOf: [resolved, siblings]} : {})};
}

export const methodId = name => `method-${name.replace(/[^a-zA-Z0-9_-]/g, '-')}`;
export const typeId = name => `type-${name}`;
export const isSharedType = name => !/^(schemas_|openrpc-|json-schema)/.test(name);

export function methodGroups(document) {
  const groups = new Map();
  for (const method of document.methods) {
    const name = method.name.includes('/') ? method.name.split('/')[0] : 'discovery';
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(method);
  }
  return [...groups].map(([name, methods]) => ({name, label: name === 'reports' ? 'Craft Reports' : name[0].toUpperCase() + name.slice(1), methods}));
}

export function referenceToc(document) {
  const escape = value => value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
  return [
    ...methodGroups(document).flatMap(group => [
      {value: escape(group.label), id: group.name, level: 2},
      ...group.methods.map(method => ({value: escape(method.name), id: methodId(method.name), level: 3})),
    ]),
    {value: 'Shared types', id: 'shared-types', level: 2},
  ];
}

export function typeInfo(document, value) {
  if (value === true) return {label: 'any'};
  if (value === false) return {label: 'never'};
  const reference = /^#\/components\/schemas\/([^/]+)$/.exec(value.$ref || '');
  if (reference) {
    const name = reference[1];
    if (isSharedType(name)) return {label: name, reference: name};
  }
  const schema = resolve(document, value);
  if (schema.type === 'array') {
    const item = typeInfo(document, schema.items ?? true);
    const label = / [|&] /.test(item.label) ? `(${item.label})` : item.label;
    return {...item, label: `${label}[]`};
  }
  if (schema.type) return {label: Array.isArray(schema.type) ? schema.type.join(' | ') : schema.type};
  for (const [keyword, separator] of [['anyOf', ' | '], ['oneOf', ' | '], ['allOf', ' & ']]) {
    if (schema[keyword]) return {label: schema[keyword].map(part => typeInfo(document, part).label).join(separator)};
  }
  return {label: 'any'};
}

export function schemaFields(document, value) {
  const schema = resolve(document, value);
  const properties = {...schema?.properties};
  const required = new Set(schema?.required || []);
  for (const part of schema?.allOf || []) {
    for (const field of schemaFields(document, part)) {
      properties[field.name] = field.schema;
      if (field.required) required.add(field.name);
    }
  }
  return Object.entries(properties).map(([name, field]) => ({name, schema: field, required: required.has(name)}));
}

export function constraints(document, value) {
  const schema = resolve(document, value);
  const keys = ['const', 'enum', 'default', 'format', 'pattern', 'minimum', 'exclusiveMinimum', 'maximum',
    'exclusiveMaximum', 'multipleOf', 'minLength', 'maxLength', 'minItems', 'maxItems', 'uniqueItems',
    'minProperties', 'maxProperties'];
  return [...keys.filter(key => Object.hasOwn(schema, key)).map(key =>
    key === 'pattern' && schema[key].length > 90 ? 'pattern in JSON Schema' : `${key}: ${JSON.stringify(schema[key])}`),
  ...(schema.allOf ? ['additional rules in JSON Schema'] : [])].join('; ');
}
