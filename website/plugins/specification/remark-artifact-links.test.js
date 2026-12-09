const assert = require('node:assert/strict');
const test = require('node:test');
const schemaLinks = require('./remark-artifact-links');

for (const format of ['md', 'mdx']) {
  test(`${format} schema links resolve from website routes with or without a trailing slash`, async () => {
    const {createProcessor} = await import('@mdx-js/mdx');
    const processor = createProcessor({format});
    const source = '**Metadata** ([JSON Schema](schemas/craft_metadata.schema.json#/$defs/Effort)) and [OpenRPC](spec/openrpc.json). [Download][contract]\n\n[contract]: ../spec/openrpc.json\n\n<a href="spec/openrpc.json" download="openrpc.json">OpenRPC JSON</a>';
    const root = processor.parse(source);
    schemaLinks()(root);
    const links = [];
    function collect(node) {
      if (node.type === 'link' || node.type === 'definition') links.push(node.url);
      if (node.type === 'html') links.push(...[...node.value.matchAll(/href="([^"]+)"/g)].map(match => match[1]));
      if (node.name === 'a') links.push(...node.attributes.filter(attribute => attribute.name === 'href').map(attribute => attribute.value));
      for (const child of node.children || []) collect(child);
    }
    collect(root);
    assert.deepEqual(links, ['pathname:///specification/schemas/craft_metadata.schema.json#/$defs/Effort', 'pathname:///specification/openrpc.json', 'pathname:///specification/openrpc.json', '/specification/openrpc.json']);
    for (const route of ['data-model', 'data-model/', 'json-schemas', 'json-schemas/']) {
      assert.equal(new URL(links[0].replace('pathname://', ''), `https://docs.test/specification/${route}`).pathname,
        '/specification/schemas/craft_metadata.schema.json');
    }
  });
}

test('other links and anchors remain unchanged', () => {
  const root = {children: [
    {type: 'html', value: '<a id="crafts"></a>'},
    {type: 'html', value: '<a href="https://example.com/schemas/test.schema.json">External</a>'},
    {type: 'mdxJsxTextElement', name: 'a', attributes: [{name: 'href', value: 'protocol.md'}]},
    {type: 'link', url: 'protocol.md'},
    {type: 'link', url: '#methods'},
    {type: 'definition', url: 'https://example.com/openrpc.json'},
  ]};
  const before = structuredClone(root);
  schemaLinks()(root);
  assert.deepEqual(root, before);
});

test('download references stay within a released specification', () => {
  const root = {children: [{type: 'definition', url: 'schemas/store.schema.json#/properties/title'}]};
  schemaLinks()(root, {path: '/repo/website/.generated-spec/v0.1.0/spec/data-model.md'});
  assert.equal(root.children[0].url, 'pathname:///specification/v0.1.0/schemas/store.schema.json#/properties/title');
});
