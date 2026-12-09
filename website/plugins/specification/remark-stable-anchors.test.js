const assert = require('node:assert/strict');
const test = require('node:test');
const stableAnchors = require('./remark-stable-anchors');

for (const format of ['md', 'mdx']) {
  test(`parsed ${format} anchors become stable heading IDs`, async () => {
    const {createProcessor} = await import('@mdx-js/mdx');
    const root = createProcessor({format}).parse('<a id="purpose"></a>\n\n## 1. Purpose\n');
    stableAnchors()(root);
    assert.equal(root.children.length, 1);
    assert.equal(root.children[0].data.hProperties.id, 'purpose');
  });
}

test('numbered headings use the explicit stable anchor without a duplicate element', () => {
  const heading = {type: 'heading', depth: 2, children: [{type: 'text', value: '2. Identifiers and syntax'}]};
  const root = {children: [{type: 'html', value: '<a id="identifiers-and-syntax"></a>'}, heading]};
  stableAnchors()(root);
  assert.deepEqual(root.children, [heading]);
  assert.equal(heading.data.hProperties.id, 'identifiers-and-syntax');
  heading.children[0].value = '3. Identifiers and syntax';
  stableAnchors()(root);
  assert.equal(heading.data.hProperties.id, 'identifiers-and-syntax');
});

test('other HTML and anchors separated from headings remain untouched', () => {
  const root = {children: [
    {type: 'html', value: '<a id="old-alias"></a>'},
    {type: 'paragraph', children: [{type: 'text', value: 'Text'}]},
    {type: 'html', value: '<div id="example"></div>'},
    {type: 'heading', depth: 2, children: [{type: 'text', value: 'Example'}]},
  ]};
  const before = structuredClone(root);
  stableAnchors()(root);
  assert.deepEqual(root, before);
});
